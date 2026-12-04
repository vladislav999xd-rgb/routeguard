"""Real row-lock tests; deliberately skipped on SQLite, executed by PostgreSQL CI."""
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection, connections
from django.test import TransactionTestCase, override_settings

from core.ai_extraction import SYSTEM_PROMPT
from core.ai_services import create_synthetic_study, generate
from core.demo import create_demo_workspace
from core.exceptions import DomainError
from core.models import AIBudget, AIGeneration, Appointment, Membership, Route, RouteStep, ScheduleSlot, Service, Workspace
from core.services import book_slot


@skipUnless(connection.vendor == "postgresql", "Requires real PostgreSQL row locks; PostgreSQL CI service executes this class.")
class PostgreSQLConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.workspace = create_demo_workspace()
        self.user = get_user_model().objects.create_user("pg-demo", is_staff=True)
        Membership.objects.create(workspace=self.workspace, user=self.user, role="admin")

    def run_threads(self, fn):
        barrier = threading.Barrier(2)
        def worker(n):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return fn(n)
            finally:
                # Each worker owns a thread-local persistent connection (CONN_MAX_AGE=60).
                # It must close it, not merely discard connections old enough to expire.
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(worker, range(2)))

    @override_settings(AI_ENABLED=True, AI_MODEL="mock", AI_EXTRACTION_MODEL="mock", AI_SCRIPT_MODEL="mock",
        AI_DAILY_TOKEN_BUDGET=1000000, AI_DAILY_USER_REQUEST_LIMIT=100, AI_DAILY_WORKSPACE_REQUEST_LIMIT=100,
        AI_WORKSPACE_REQUEST_LIMIT=100, AI_USER_REQUEST_LIMIT=100, AI_RETRIES=0,
        AI_MAX_OUTPUT_TOKENS=100, AI_ADDITIONAL_TOKEN_RESERVE=0, AI_FALLBACK_ENABLED=False)
    @patch("core.ai_services.LLMClient.generate_json")
    def test_two_requests_cannot_overreserve_project_budget(self, transport):
        studies = [create_synthetic_study(self.workspace, patient.pk) for patient in self.workspace.patients.all()[:2]]
        context = {"source_text":studies[0].conclusion,
            "services":dict(Service.objects.filter(workspace=self.workspace).values_list("id", "name")),
            "reference_date":studies[0].study_date.isoformat()}
        raw = json.dumps(context, ensure_ascii=False, sort_keys=True)
        reserve = len(raw.encode()) + len(SYSTEM_PROMPT.encode()) + 3000 + 100
        def response(*args, **kwargs):
            time.sleep(.2)
            return SimpleNamespace(payload={"assignments":[], "clarifications":[]}, model="mock",
                prompt_tokens=30, completion_tokens=20, additional_tokens=0, usage_details={}, attempts=1)
        transport.side_effect = response
        def attempt(n):
            try:
                row = generate(Workspace.objects.get(pk=self.workspace.pk), get_user_model().objects.get(pk=self.user.pk), "extraction", studies[n])
                return row.status
            except DomainError as exc:
                return exc.status_code
        with override_settings(AI_PROJECT_TOKEN_BUDGET=reserve + 1):
            results = self.run_threads(attempt)
        self.assertCountEqual(results, ["validated", 429])
        self.assertEqual(transport.call_count, 1)
        self.assertEqual(AIGeneration.objects.count(), 1)
        counter = AIBudget.objects.get(pk="project")
        self.assertEqual(counter.reserved_tokens, 0)
        self.assertEqual(counter.used_tokens, 50)

    def test_two_bookings_create_one_active_appointment(self):
        route = Route.objects.filter(workspace=self.workspace, status="active").first()
        step = route.steps.first()
        step.predecessor_sequences = []
        step.status = RouteStep.Status.PENDING
        step.save()
        # Choose a clean independent step; clear fixture appointments and restore slots.
        ids = list(step.appointments.values_list("slot_id", flat=True))
        step.appointments.all().delete()
        ScheduleSlot.objects.filter(pk__in=ids).update(status="free")
        slots = list(ScheduleSlot.objects.filter(workspace=self.workspace, service=step.service,
            status="free", starts_at__gt=self.workspace.reference_now()).order_by("starts_at")[:2])
        self.assertEqual(len(slots), 2)
        def attempt(n):
            try:
                book_slot(Workspace.objects.get(pk=self.workspace.pk), step.pk, slots[n].pk,
                    get_user_model().objects.get(pk=self.user.pk))
                return "booked"
            except DomainError:
                return "rejected"
        self.assertCountEqual(self.run_threads(attempt), ["booked", "rejected"])
        self.assertEqual(Appointment.objects.filter(step=step, status="scheduled").count(), 1)
