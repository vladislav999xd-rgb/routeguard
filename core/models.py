from __future__ import annotations

import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone


class Workspace(models.Model):
    class Kind(models.TextChoices):
        PERSISTENT = "persistent", "Постоянное"
        DEMO = "demo", "Гостевое демо"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=160)
    kind = models.CharField(max_length=16, choices=Kind.choices, default=Kind.PERSISTENT)
    demo_date = models.DateField(default=timezone.localdate)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    @property
    def working_date(self):
        return self.demo_date if self.kind == self.Kind.DEMO else timezone.localdate()

    def reference_now(self) -> datetime:
        current = timezone.localtime()
        if self.kind == self.Kind.DEMO:
            return timezone.make_aware(datetime.combine(self.demo_date, current.time().replace(tzinfo=None)), ZoneInfo(settings.TIME_ZONE))
        return current

    def __str__(self) -> str:
        return self.name


class Membership(models.Model):
    class Role(models.TextChoices):
        ADMIN = "admin", "Администратор"
        COORDINATOR = "coordinator", "Координатор"
        FRONT_DESK = "front_desk", "Администратор-координатор"
        MANAGER = "manager", "Руководитель"

    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="routeguard_memberships")
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.COORDINATOR)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["workspace", "user"], name="uq_workspace_user")]


class Employee(models.Model):
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="employees")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="employee_profiles")
    full_name = models.CharField(max_length=180)
    role = models.CharField(max_length=80, default="Координатор")
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["full_name"]
        constraints = [models.UniqueConstraint(fields=["workspace", "full_name"], name="uq_employee_name_workspace")]

    def __str__(self) -> str:
        return self.full_name


class Patient(models.Model):
    class ContactMethod(models.TextChoices):
        NONE = "none", "Не указан"
        PHONE = "phone", "Телефон"
        SMS = "sms", "Сообщение"

    class ContactTime(models.TextChoices):
        ANY = "any", "Любое время"
        MORNING = "morning", "Утро"
        AFTERNOON = "afternoon", "День"
        EVENING = "evening", "Вечер"

    class CommunicationRestriction(models.TextChoices):
        NONE = "none", "Нет ограничений"
        NO_CALLS = "no_calls", "Не звонить"
        PREFERRED_TIME_ONLY = "preferred_time_only", "Только в предпочтительное время"
        DO_NOT_CONTACT = "do_not_contact", "Не связываться"

    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="patients")
    code = models.CharField(max_length=24)
    full_name = models.CharField(max_length=180)
    normalized_name = models.CharField(max_length=180, editable=False)
    birth_date = models.DateField()
    contact_phone = models.CharField(max_length=40, blank=True)
    contact_allowed = models.BooleanField(default=False)
    preferred_contact_method = models.CharField(max_length=12, choices=ContactMethod.choices, default=ContactMethod.NONE)
    preferred_contact_time = models.CharField(max_length=12, choices=ContactTime.choices, default=ContactTime.ANY)
    communication_restriction = models.CharField(max_length=24, choices=CommunicationRestriction.choices, default=CommunicationRestriction.NONE)

    class Meta:
        ordering = ["code"]
        constraints = [
            models.UniqueConstraint(fields=["workspace", "code"], name="uq_patient_code_workspace"),
            models.UniqueConstraint(fields=["workspace", "normalized_name", "birth_date"], name="uq_patient_identity_workspace"),
        ]

    def save(self, *args, **kwargs):
        self.full_name = " ".join(self.full_name.split())
        self.normalized_name = self.full_name.casefold()
        super().save(*args, **kwargs)


class Study(models.Model):
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="studies")
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="studies")
    uid = models.CharField(max_length=100)
    study_type = models.CharField(max_length=120)
    study_date = models.DateField()
    conclusion = models.TextField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["workspace", "uid"], name="uq_study_uid_workspace")]


class Service(models.Model):
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="services")
    name = models.CharField(max_length=160)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["workspace", "name"], name="uq_service_name_workspace")]


class ServicePrice(models.Model):
    """Rouble price effective from a clinic calendar date, scoped through the service."""
    service = models.ForeignKey(Service, on_delete=models.CASCADE, related_name="prices")
    valid_from = models.DateField()
    amount = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["service", "valid_from"], name="uq_service_price_date"),
            models.CheckConstraint(condition=Q(amount__gte=0), name="service_price_nonnegative"),
        ]


class Facility(models.Model):
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="facilities")
    name = models.CharField(max_length=160)
    address = models.CharField(max_length=240, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["workspace", "name"], name="uq_facility_name_workspace")]


class Specialist(models.Model):
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="specialists")
    full_name = models.CharField(max_length=180)
    service = models.ForeignKey(Service, on_delete=models.PROTECT, related_name="specialists")


class Route(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Черновик"
        ACTIVE = "active", "В работе"
        COMPLETED = "completed", "Завершён"
        CANCELLED = "cancelled", "Отменён"

    class Attention(models.TextChoices):
        NONE = "", "Нет"
        NO_CONFIRMATION = "no_confirmation", "Требуется подтверждение"
        NO_ASSIGNEE = "no_assignee", "Нет ответственного"
        NO_SLOT = "no_slot", "Нет подходящего слота"
        CANCELLED = "cancelled", "Запись отменена"
        MISSED = "missed", "Неявка"
        NO_DOCUMENT = "no_document", "Нет подтверждения"
        DUE_SOON = "due_soon", "Срок приближается"
        OVERDUE = "overdue", "Срок истёк"

    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="routes")
    patient = models.ForeignKey(Patient, on_delete=models.PROTECT, related_name="routes")
    study = models.ForeignKey(Study, on_delete=models.PROTECT, related_name="routes")
    assignee = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="routes")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT)
    attention_reason = models.CharField(max_length=24, choices=Attention.choices, blank=True)
    due_date = models.DateField()
    return_reason = models.CharField(max_length=240, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["due_date", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "study"],
                condition=Q(status__in=["draft", "active"]),
                name="uq_active_route_per_study",
            )
        ]


class CoursePlan(models.Model):
    """One explicit, ordered synthetic course per route. Never infer one from service names."""
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE)
    route = models.OneToOneField(Route, related_name="course", on_delete=models.CASCADE)
    source_uid = models.CharField(max_length=64)
    initial_plan = models.JSONField()
    check_dates = models.JSONField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["workspace", "source_uid"], name="uq_course_source")]


class RouteStep(models.Model):
    def prerequisites_met(self):
        return self.status == self.Status.COMPLETED and (
            not self.confirmation_required or self.documents.filter(workspace_id=self.workspace_id).exists()
        )

    class Status(models.TextChoices):
        PENDING = "pending", "Ожидает"
        SCHEDULED = "scheduled", "Запланирован"
        COMPLETED = "completed", "Выполнен"
        CANCELLED = "cancelled", "Отменён"

    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="steps")
    route = models.ForeignKey(Route, on_delete=models.CASCADE, related_name="steps")
    sequence = models.PositiveSmallIntegerField()
    predecessor_sequences = models.JSONField(null=True, blank=True)
    title = models.CharField(max_length=240)
    service = models.ForeignKey(Service, on_delete=models.PROTECT, related_name="steps")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    required = models.BooleanField(default=True)
    confirmation_required = models.BooleanField(default=False)
    due_date = models.DateField()
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["sequence"]
        constraints = [models.UniqueConstraint(fields=["route", "sequence"], name="uq_route_step_sequence")]


class ScheduleSlot(models.Model):
    class Status(models.TextChoices):
        FREE = "free", "Свободен"
        BUSY = "busy", "Занят"
        BLOCKED = "blocked", "Недоступен"

    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="slots")
    service = models.ForeignKey(Service, on_delete=models.PROTECT, related_name="slots")
    specialist = models.ForeignKey(Specialist, on_delete=models.PROTECT, related_name="slots")
    facility = models.ForeignKey(Facility, on_delete=models.PROTECT, related_name="slots")
    starts_at = models.DateTimeField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.FREE)

    class Meta:
        ordering = ["starts_at"]
        constraints = [models.UniqueConstraint(fields=["workspace", "specialist", "starts_at"], name="uq_specialist_slot_time")]


class Appointment(models.Model):
    class Status(models.TextChoices):
        SCHEDULED = "scheduled", "Запланирована"
        COMPLETED = "completed", "Выполнена"
        CANCELLED = "cancelled", "Отменена"
        MISSED = "missed", "Неявка"

    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="appointments")
    step = models.ForeignKey(RouteStep, on_delete=models.CASCADE, related_name="appointments")
    slot = models.ForeignKey(ScheduleSlot, on_delete=models.PROTECT, related_name="appointments")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.SCHEDULED)
    reason = models.CharField(max_length=240, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["step"], condition=Q(status="scheduled"), name="uq_scheduled_appointment_step"),
            models.UniqueConstraint(fields=["slot"], condition=Q(status="scheduled"), name="uq_scheduled_appointment_slot"),
        ]


class AppointmentFeedEvent(models.Model):
    """Synthetic exchange fixture; no real MIS connector or patient document payload."""

    class Source(models.TextChoices):
        SYNTHETIC = "synthetic", "Синтетический источник"

    class State(models.TextChoices):
        SCHEDULED = "scheduled", "Запланировано"
        RESCHEDULED = "rescheduled", "Перенесено"
        CANCELLED = "cancelled", "Отменено"
        MISSED = "missed", "Неявка подтверждена источником"
        ATTENDED = "attended", "Посещение состоялось"
        UNKNOWN = "unknown", "Состояние неизвестно"

    class BookingActor(models.TextChoices):
        DOCTOR = "doctor", "Врач"
        PATIENT = "patient", "Пациент"
        FRONT_DESK = "front_desk", "Администратор"
        UNKNOWN = "unknown", "Неизвестно"

    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="appointment_feed_events")
    source = models.CharField(max_length=16, choices=Source.choices, default=Source.SYNTHETIC)
    event_uid = models.CharField(max_length=100)
    appointment_uid = models.CharField(max_length=100)
    patient = models.ForeignKey(Patient, on_delete=models.PROTECT, related_name="appointment_feed_events")
    step = models.ForeignKey(RouteStep, null=True, blank=True, on_delete=models.PROTECT, related_name="appointment_feed_events")
    assignment_uid = models.CharField(max_length=100, blank=True)
    service = models.ForeignKey(Service, on_delete=models.PROTECT, related_name="appointment_feed_events")
    starts_at = models.DateTimeField(null=True, blank=True)
    state = models.CharField(max_length=16, choices=State.choices)
    booking_actor = models.CharField(max_length=16, choices=BookingActor.choices, default=BookingActor.UNKNOWN)
    observed_at = models.DateTimeField()
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["workspace", "source", "event_uid"], name="uq_appointment_feed_event_uid")]
        indexes = [models.Index(fields=["workspace", "source", "appointment_uid", "observed_at"], name="idx_appointment_feed_latest")]


class Task(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Открыта"
        DONE = "done", "Выполнена"
        CANCELLED = "cancelled", "Отменена"

    class Kind(models.TextChoices):
        CALLBACK = "callback", "Повторный звонок"
        FOLLOW_UP = "follow_up", "Следующее действие"
        REVIEW = "review", "Проверка"

    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="tasks")
    route = models.ForeignKey(Route, on_delete=models.CASCADE, related_name="tasks")
    assignee = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="tasks")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    title = models.CharField(max_length=240)
    due_at = models.DateTimeField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["due_at", "id"]


class ContactResult(models.Model):
    class Outcome(models.TextChoices):
        REACHED = "reached", "Контакт установлен"
        SLOT_AGREED = "slot_agreed", "Время согласовано"
        CALLBACK = "callback", "Нужно перезвонить"
        NO_ANSWER = "no_answer", "Нет ответа"
        DECLINED = "declined", "Отказ от разговора"
        REFUSED_VISIT = "refused_visit", "Отказ от посещения"
        NEEDS_DOCTOR = "needs_doctor", "Требуется медицинский специалист"
        NO_SUITABLE_TIME = "no_suitable_time", "Не удалось подобрать время"
        ALREADY_BOOKED = "already_booked", "Уже записан"
        EXAMINED_ELSEWHERE = "examined_elsewhere", "Обследован в другой организации"
        RESCHEDULE_REQUESTED = "reschedule_requested", "Просит перенести посещение"
        OTHER_ORGANISATIONAL = "other_organisational", "Другой организационный ответ"

    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="contacts")
    route = models.ForeignKey(Route, on_delete=models.CASCADE, related_name="contacts")
    employee = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="contacts")
    outcome = models.CharField(max_length=20, choices=Outcome.choices)
    note = models.CharField(max_length=500, blank=True)
    callback_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class Document(models.Model):
    class Kind(models.TextChoices):
        CONCLUSION = "conclusion", "Врачебное заключение"
        REFERRAL = "referral", "Направление"
        RESULT = "result", "Результат исследования"
        CONFIRMATION = "confirmation", "Подтверждение этапа"

    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="documents")
    step = models.ForeignKey(RouteStep, on_delete=models.CASCADE, related_name="documents")
    label = models.CharField(max_length=240)
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.CONFIRMATION)
    synthetic = models.BooleanField(default=True)
    file_name = models.CharField(max_length=180, blank=True)
    content_type = models.CharField(max_length=80, blank=True)
    content = models.BinaryField(null=True, blank=True)
    size = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)


class Comment(models.Model):
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="comments")
    route = models.ForeignKey(Route, on_delete=models.CASCADE, related_name="comments")
    author = models.CharField(max_length=180)
    body = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)


class AuditEvent(models.Model):
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="events")
    route = models.ForeignKey(Route, null=True, blank=True, on_delete=models.CASCADE, related_name="events")
    event_type = models.CharField(max_length=40)
    message = models.CharField(max_length=500)
    author = models.CharField(max_length=180)
    occurred_at = models.DateTimeField(auto_now_add=True)
    demo_date = models.DateField()

    class Meta:
        ordering = ["-occurred_at", "-id"]


class ActionKey(models.Model):
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="action_keys")
    action = models.CharField(max_length=60)
    key = models.CharField(max_length=100)
    response = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["workspace", "action", "key"], name="uq_action_idempotency")]


class AIBudget(models.Model):
    """One server-wide reservation counter, locked before every external request."""
    name = models.CharField(max_length=32, primary_key=True, default="project")
    reserved_tokens = models.PositiveBigIntegerField(default=0)
    used_tokens = models.PositiveBigIntegerField(default=0)


class AIWorkspaceSettings(models.Model):
    workspace = models.OneToOneField(Workspace, on_delete=models.CASCADE, related_name="ai_settings")
    enabled = models.BooleanField(default=True)
    script_model = models.CharField(max_length=160, blank=True)
    extraction_model = models.CharField(max_length=160, blank=True)
    request_limit = models.PositiveIntegerField(default=20)


class AIGeneration(models.Model):
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="ai_generations")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    route = models.ForeignKey(Route, null=True, blank=True, on_delete=models.CASCADE)
    study = models.ForeignKey(Study, null=True, blank=True, on_delete=models.CASCADE)
    kind = models.CharField(max_length=20)
    fingerprint = models.CharField(max_length=64)
    status = models.CharField(max_length=20, default="pending")
    model = models.CharField(max_length=160, blank=True)
    returned_model = models.CharField(max_length=160, blank=True)
    prompt_version = models.CharField(max_length=24, default="v1")
    result = models.JSONField(default=dict)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    reserved_tokens = models.PositiveIntegerField(default=0)
    estimated_cost = models.DecimalField(max_digits=16, decimal_places=6, default=0)
    duration_ms = models.PositiveIntegerField(default=0)
    error_code = models.CharField(max_length=40, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="ai_reviews")
    source_hash = models.CharField(max_length=64, blank=True)
    additional_tokens = models.PositiveIntegerField(default=0)
    usage_details = models.JSONField(default=dict)
    reservation_status = models.CharField(max_length=20, default="held")
    reconciliation_note = models.CharField(max_length=240, blank=True)
    reconciled_at = models.DateTimeField(null=True, blank=True)
    reconciled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="ai_reconciliations")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["workspace", "kind", "fingerprint"], name="uq_ai_generation_fingerprint")]


from .clinical_models import GuidelineDocument, ClinicalDeadlineRule, MedicalReviewer, ClinicalDeadlineProposal  # noqa: E402,F401
from .terminology_models import MedicalTermMapping  # noqa: E402,F401
