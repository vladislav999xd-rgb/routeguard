"""Synthetic-only regression coverage for clinical routing and booking gates."""
from datetime import date, datetime, time
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from core.ai_services import clinical_routing_clearance, create_synthetic_study, extraction_source_hash, review
from core.ai_monitor import monitor_route
from core.clinical_deadlines import approve_deadline, checksum, determine_deadline, propose_deadline, revise_clinical_deadline
from core.clinical_models import ClinicalDeadlineRule, GuidelineDocument, MedicalReviewer
from core.demo import create_demo_workspace
from core.exceptions import DomainError
from core.models import AIGeneration, Membership, Route, RouteStep, ScheduleSlot, Service, Task
from core.services import book_slot, clinical_slot_bounds, request_slot_task


class RouteClinicalSafetyTests(TestCase):
    def setUp(self):
        self.workspace = create_demo_workspace()
        self.user = get_user_model().objects.create_user("clinical-safety-admin", is_staff=True)
        Membership.objects.create(workspace=self.workspace, user=self.user, role="admin")
        self.patient = self.workspace.patients.first()

    def _extraction(self, study):
        item = {"id":"first", "title":"Консультация по результатам", "kind":"consultation",
            "service_id":Service.objects.get(workspace=self.workspace, name="Консультация по результатам").pk,
            "quote":"Консультация по результатам через 3 дня.", "due_date":"2026-12-07",
            "date_quote":"через 3 дня", "depends_on":[], "dependency_quote":None, "condition":None}
        row = AIGeneration.objects.create(workspace=self.workspace, user=self.user, study=study,
            kind="extraction", fingerprint="e"*64, status="validated",
            source_hash=extraction_source_hash(study), result={"assignments":[item], "clarifications":[]})
        return row, item

    def _clinical_context(self, study, value=False):
        quote = "Экстренных состояний нет." if value is False else "Врач отметил экстренную ситуацию."
        return AIGeneration.objects.create(workspace=self.workspace, user=self.user, study=study,
            kind="clinical_context", fingerprint="c"*64, status="validated",
            source_hash=checksum(study.conclusion), result={"emergency":{"value":value,"quote":quote}})

    def test_direct_review_requires_documented_routine_status_even_with_physician_date(self):
        study = create_synthetic_study(self.workspace, self.patient.pk, "with_dates")
        row, item = self._extraction(study)
        client = APIClient()
        client.force_authenticate(self.user)
        path = f"/api/ai/generations/{row.pk}/review/"
        payload = {"confirmed":True, "assignments":[item]}
        self.assertEqual(client.post(path, payload, format="json").status_code, 400)
        self.assertFalse(Route.objects.filter(workspace=self.workspace, study=study).exists())
        self._clinical_context(study)
        self.assertEqual(client.post(path, payload, format="json").status_code, 200)
        self.assertEqual(Route.objects.get(workspace=self.workspace, study=study).status, "draft")

    def test_explicit_emergency_overrides_unsupported_false_fact(self):
        study = create_synthetic_study(self.workspace, self.patient.pk, "excluded")
        self.assertFalse(clinical_routing_clearance(self.workspace, study, {"id":"a", "due_date":"2026-12-07"}))
        self.assertFalse(Route.objects.filter(workspace=self.workspace, study=study).exists())

    def test_emergency_with_physician_date_is_excluded_before_routing(self):
        source = "Врач отметил экстренную ситуацию. Повторный приём через 3 дня."
        assignment = {"id":"a", "title":"Повторный приём", "kind":"follow_up",
            "quote":"Повторный приём через 3 дня.", "due_date":"2026-12-07", "date_quote":"через 3 дня"}
        result, _ = determine_deadline(self.workspace, source, date(2026,12,4), assignment,
            {"emergency":{"value":True,"quote":"Врач отметил экстренную ситуацию."}})
        self.assertEqual(result["applicability_status"], "medical_review_required")
        self.assertEqual(result["deadline_source"], "unknown")

    def test_direct_route_confirmation_rechecks_clinical_status(self):
        study = create_synthetic_study(self.workspace, self.patient.pk, "with_dates")
        row, item = self._extraction(study)
        context = self._clinical_context(study)
        route = review(self.workspace, self.user, row.pk, [item])
        context.result = {}
        context.save(update_fields=["result"])
        client = APIClient()
        client.force_authenticate(self.user)
        self.assertEqual(client.post(f"/api/routes/{route.pk}/confirm/", {}, format="json").status_code, 400)
        route.refresh_from_db()
        self.assertEqual(route.status, Route.Status.DRAFT)

    def test_operator_cannot_confirm_ai_route_through_direct_api(self):
        study = create_synthetic_study(self.workspace, self.patient.pk, "with_dates")
        row, item = self._extraction(study)
        self._clinical_context(study)
        route = review(self.workspace, self.user, row.pk, [item])
        operator = get_user_model().objects.create_user("unprivileged-operator", is_staff=True)
        client = APIClient()
        client.force_authenticate(operator)
        session = client.session
        session["routeguard_workspace_id"] = str(self.workspace.pk)
        session.save()
        self.assertEqual(client.post(f"/api/routes/{route.pk}/confirm/", {}, format="json").status_code, 403)
        route.refresh_from_db()
        self.assertEqual(route.status, Route.Status.DRAFT)


class ClinicalSlotWindowTests(TestCase):
    def setUp(self):
        with patch("core.demo.timezone.localdate", return_value=date(2026, 12, 4)):
            self.workspace = create_demo_workspace()
        self.user = get_user_model().objects.create_user("clinical-slot-reviewer", is_staff=True)
        Membership.objects.create(workspace=self.workspace, user=self.user, role="admin")
        MedicalReviewer.objects.create(workspace=self.workspace, user=self.user, verified=True,
            verification_reference="SYNTHETIC QUALIFICATION CHECK")
        self.study = create_synthetic_study(self.workspace, self.workspace.patients.first().pk, "without_dates")
        self.service = Service.objects.get(workspace=self.workspace, name="Повторный приём")
        self.assignment = {"id":"a", "title":"Повторный приём", "kind":"follow_up",
            "quote":"Повторный приём.", "due_date":None}
        text = "СИНТЕТИЧЕСКАЯ ТЕСТОВАЯ ФИКСТУРА, НЕ КЛИНИЧЕСКАЯ РЕКОМЕНДАЦИЯ. Проверяемый интервал 5–7 дней после события."
        doc = GuidelineDocument.objects.create(workspace=self.workspace, identifier="SYNTHETIC-SLOT-TEST",
            version="1", title="Учебная фикстура", approval_year=2026, current=True, full_section=True, icd_codes=["I10"],
            age_category="взрослый", source_url="https://cr.minzdrav.gov.ru/", section="test",
            source_text=text, checksum=checksum(text), expert_verified=True, verified_by=self.user)
        ClinicalDeadlineRule.objects.create(workspace=self.workspace, guideline=doc,
            identifier="SLOT-RULE", assignment_kind="follow_up", service_name="Повторный приём",
            diagnosis_codes=["I10"], conditions={}, required_information=[], exclusions={},
            reference_event="event:visit", minimum_interval=5, maximum_interval=7, unit="days",
            evidence_quote="Проверяемый интервал 5–7 дней после события.", expert_verified=True, verified_by=self.user)
        context = {"icd_codes":{"value":["I10"],"quote":"код I10."},
            "age_category":{"value":"взрослый","quote":"Возрастная категория: взрослый."},
            "event:visit":{"value":"2026-12-04","quote":"Событие первичного приёма: 04.12.2026."},
            "emergency":{"value":False,"quote":"Экстренных состояний нет."}}
        self.proposal = propose_deadline(self.workspace, self.study, self.assignment, context)
        approve_deadline(self.workspace, self.user, self.proposal.pk, "2026-12-11", simulation=True)
        self.route = Route.objects.create(workspace=self.workspace, patient=self.study.patient,
            study=self.study, status=Route.Status.ACTIVE, due_date=date(2026,12,11))
        self.step = RouteStep.objects.create(workspace=self.workspace, route=self.route,
            sequence=1, title="Повторный приём", service=self.service, due_date=date(2026,12,11))
        self.proposal.step = self.step
        self.proposal.save(update_fields=["step"])

    def _slot(self, day):
        specialist = self.workspace.specialists.get(service=self.service)
        starts_at = timezone.make_aware(datetime.combine(date(2026,12,day), time(14,0)))
        return ScheduleSlot.objects.create(workspace=self.workspace, service=self.service,
            specialist=specialist, facility=self.workspace.facilities.first(), starts_at=starts_at)

    def test_booking_before_and_after_window_rejected_inside_accepted(self):
        self.assertEqual(clinical_slot_bounds(self.workspace, self.step), (date(2026,12,9),date(2026,12,11)))
        early, inside, late = self._slot(8), self._slot(10), self._slot(12)
        for slot in (early, late):
            with self.assertRaises(DomainError):
                book_slot(self.workspace, self.step.pk, slot.pk, self.user)
        client = APIClient()
        client.force_authenticate(self.user)
        offered = client.get(f"/api/schedule/?step={self.step.pk}&available=1").data
        ids = {row["id"] for row in offered}
        self.assertIn(inside.pk, ids)
        self.assertNotIn(early.pk, ids)
        self.assertNotIn(late.pk, ids)
        self.assertEqual(book_slot(self.workspace, self.step.pk, inside.pk, self.user)["appointment_id"],
            self.step.appointments.get().pk)

    def test_no_suitable_slot_creates_one_explicit_task(self):
        self.workspace.slots.filter(service=self.service,
            starts_at__date__gte=date(2026,12,9), starts_at__date__lte=date(2026,12,11)).delete()
        client = APIClient()
        client.force_authenticate(self.user)
        path = f"/api/steps/{self.step.pk}/no-slot/"
        self.assertEqual(client.get(f"/api/schedule/?step={self.step.pk}&available=1").status_code, 200)
        self.assertFalse(Task.objects.filter(workspace=self.workspace, route=self.route).exists())
        self.assertEqual(monitor_route(self.workspace, self.route.pk)[0]["reason"], "no_slot")
        self.assertEqual(client.post(path, {}, format="json").status_code, 201)
        self.assertEqual(client.post(path, {}, format="json").status_code, 201)
        self.assertEqual(Task.objects.filter(workspace=self.workspace, route=self.route,
            kind=Task.Kind.FOLLOW_UP, status=Task.Status.OPEN, title__icontains="слота").count(), 1)
        other = RouteStep.objects.create(workspace=self.workspace, route=self.route, sequence=2,
            title=self.step.title, service=self.service, due_date=self.step.due_date, predecessor_sequences=[])
        self.workspace.slots.filter(service=self.service, starts_at__date__lte=date(2026,12,11)).delete()
        self.assertEqual(client.post(f"/api/steps/{other.pk}/no-slot/", {}, format="json").status_code, 201)
        self.assertEqual(Task.objects.filter(workspace=self.workspace, route=self.route,
            kind=Task.Kind.FOLLOW_UP, status=Task.Status.OPEN, title__icontains="слота").count(), 2)
        self._slot(10)
        self.assertEqual(client.post(path, {}, format="json").status_code, 409)

    def test_deactivated_source_blocks_booking(self):
        self.proposal.rule.guideline.current = False
        self.proposal.rule.guideline.save(update_fields=["current"])
        with self.assertRaises(DomainError):
            book_slot(self.workspace, self.step.pk, self._slot(10).pk, self.user)

    def test_selected_target_limits_booking_until_medical_revision(self):
        revised = revise_clinical_deadline(self.workspace, self.user, self.proposal.pk,
            "2026-12-10", "СИНТЕТИЧЕСКОЕ ТЕСТОВОЕ согласование более раннего срока", simulation=True)
        self.step.refresh_from_db()
        self.assertEqual(self.step.due_date, date(2026,12,10))
        self.assertEqual((revised.result["previous_selected_date"], revised.result["selected_date"]),
            ("2026-12-11", "2026-12-10"))
        self.assertEqual(clinical_slot_bounds(self.workspace, self.step), (date(2026,12,9),date(2026,12,10)))
        with self.assertRaises(DomainError):
            book_slot(self.workspace, self.step.pk, self._slot(11).pk, self.user)
        self.assertTrue(book_slot(self.workspace, self.step.pk, self._slot(9).pk, self.user)["appointment_id"])
