from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase

from core.ai_monitor import monitor_route
from core.ai_services import create_synthetic_study, review, synthetic_source, extraction_source_hash
from core.ai_extraction import validate_extraction
from core.clinical_deadlines import checksum
from core.exceptions import DomainError
from core.models import AIGeneration, Membership, Patient, Route, RouteStep, Service, Task, Workspace


class AIMonitorTests(TestCase):
    def setUp(self):
        self.workspace = Workspace.objects.create(name="Synthetic", kind="demo", demo_date=date(2026, 12, 4))
        self.patient = Patient.objects.create(workspace=self.workspace, code="SYN", full_name="Синтетический Пациент", birth_date=date(1990, 1, 1))
        self.study = create_synthetic_study(self.workspace, self.patient.pk)
        self.service = Service.objects.get(workspace=self.workspace, name="Консультация по результатам")
        self.route = Route.objects.create(workspace=self.workspace, patient=self.patient, study=self.study,
                                          due_date=date(2026, 12, 7), status="active")
        self.step = RouteStep.objects.create(workspace=self.workspace, route=self.route, service=self.service,
            sequence=1, title=self.service.name, due_date=self.route.due_date, predecessor_sequences=[])

    def test_monitor_idempotent_after_task_completed(self):
        first = monitor_route(self.workspace, self.route.pk)
        self.assertEqual(first[0]["reason"], "no_slot")
        Task.objects.filter(pk=first[0]["task_id"]).update(status="done")
        self.assertEqual(monitor_route(self.workspace, self.route.pk), [])
        self.assertEqual(self.route.tasks.count(), 1)

    def test_foreign_workspace_and_draft_ignored(self):
        other = Workspace.objects.create(name="Other")
        self.assertEqual(monitor_route(other, self.route.pk), [])
        self.route.status = "draft"
        self.route.save()
        self.assertEqual(monitor_route(self.workspace, self.route.pk), [])

    def test_completed_requires_document(self):
        self.step.status = "completed"
        self.step.confirmation_required = True
        self.step.save()
        self.assertEqual(monitor_route(self.workspace, self.route.pk)[0]["reason"], "no_document")

    def test_synthetic_study_idempotent_and_tamper_detected(self):
        self.assertEqual(create_synthetic_study(self.workspace, self.patient.pk).pk, self.study.pk)
        self.study.conclusion = "Arbitrary text"
        with self.assertRaises(DomainError):
            synthetic_source(self.study)

    def test_review_creates_parallel_draft_and_is_idempotent(self):
        self.route.delete()
        self.study = create_synthetic_study(self.workspace, self.patient.pk, "with_dates")
        user = get_user_model().objects.create_user(username="demonstrator", is_staff=True)
        Membership.objects.create(workspace=self.workspace, user=user, role="admin")
        item = {"id": "a", "title": self.service.name, "service_id": self.service.pk,
                "kind": "consultation", "quote": "Консультация по результатам через 3 дня.",
                "due_date": "2026-12-07", "date_quote": "через 3 дня", "depends_on": [],
                "dependency_quote": None, "condition": None}
        result = validate_extraction({"assignments": [item], "clarifications": []}, self.study.conclusion,
                                    {self.service.pk: self.service.name}, self.study.study_date)
        row = AIGeneration.objects.create(workspace=self.workspace, user=user, study=self.study,
                    kind="extraction", fingerprint="a" * 64, status="validated", result=result, source_hash=extraction_source_hash(self.study))
        AIGeneration.objects.create(workspace=self.workspace, user=user, study=self.study,
                    kind="clinical_context", fingerprint="c" * 64, status="validated",
                    source_hash=checksum(self.study.conclusion),
                    result={"emergency":{"value":False,"quote":"Экстренных состояний нет."}})
        route = review(self.workspace, user, row.pk, [item])
        self.assertEqual(route.status, "draft")
        self.assertEqual(route.steps.get().predecessor_sequences, [])
        self.assertEqual(review(self.workspace, user, row.pk, [item]).pk, route.pk)

    def test_review_rejects_unresolved_clarification(self):
        user = get_user_model().objects.create_user(username="demonstrator", is_staff=True)
        Membership.objects.create(workspace=self.workspace, user=user, role="admin")
        row = AIGeneration.objects.create(workspace=self.workspace, user=user, study=self.study,
                    kind="extraction", fingerprint="b" * 64, status="validated", result={"clarifications": ["Вопрос врачу"]})
        with self.assertRaises(DomainError):
            review(self.workspace, user, row.pk, [])
