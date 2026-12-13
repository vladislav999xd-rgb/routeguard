"""One isolated end-to-end organisational cycle with explicit synthetic inputs.

No provider request is made. The medical reviewer identity and every AI result
in this test are clearly labelled fixtures, not a medical recommendation.
"""

from datetime import date, datetime, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from core.ai_monitor import monitor_route
from core.ai_services import create_synthetic_study, extraction_source_hash, review
from core.appointment_sync import reconcile_route_appointments, record_synthetic_appointment_event
from core.clinical_deadlines import checksum
from core.clinical_models import MedicalReviewer
from core.demo import create_demo_workspace
from core.exceptions import DomainError
from core.models import AIGeneration, Appointment, ContactResult, Membership, Route, RouteStep, ScheduleSlot, Service, Task
from core.organisational_analytics import organisational_snapshot
from core.services import book_slot, complete_step, confirm_route, save_contact


@override_settings(AI_ENABLED=False)
class ReleaseCycle211Tests(TestCase):
    def test_synthetic_conclusion_to_restored_and_completed_route(self):
        # Generate the slots on the same calendar as the fixed synthetic conclusion.
        with patch("core.demo.timezone.localdate", return_value=date(2026, 12, 4)):
            workspace = create_demo_workspace()
        patient = workspace.patients.get(code="P002")
        medical_user = get_user_model().objects.create_user("release-medical-reviewer", is_staff=True)
        front_desk = get_user_model().objects.create_user("release-front-desk")
        Membership.objects.create(workspace=workspace, user=medical_user, role=Membership.Role.ADMIN)
        Membership.objects.create(workspace=workspace, user=front_desk, role=Membership.Role.FRONT_DESK)
        MedicalReviewer.objects.create(workspace=workspace, user=medical_user, verified=True,
            verification_reference="SYNTHETIC TEST ROLE, NOT REAL CREDENTIALS")

        study = create_synthetic_study(workspace, patient.pk, "with_dates")
        assignments = [
            {"id": "first", "title": "Консультация по результатам", "kind": "follow_up",
             "service_id": Service.objects.get(workspace=workspace, name="Консультация по результатам").pk,
             "quote": "Консультация по результатам через 3 дня.", "due_date": "2026-12-07",
             "date_quote": "через 3 дня", "depends_on": [], "dependency_quote": None, "condition": None},
            {"id": "second", "title": "Контрольное исследование", "kind": "examination",
             "service_id": Service.objects.get(workspace=workspace, name="Контрольное исследование").pk,
             "quote": "Контрольное исследование 15.12.2026.", "due_date": "2026-12-15",
             "date_quote": "15.12.2026", "depends_on": [], "dependency_quote": None, "condition": None},
        ]
        # Explicit test payload stands in for extraction and clinical context.
        AIGeneration.objects.create(workspace=workspace, user=medical_user, study=study,
            kind="clinical_context", fingerprint="c" * 64, status="validated",
            source_hash=checksum(study.conclusion),
            result={"emergency": {"value": False, "quote": "Экстренных состояний нет."}})
        extracted = AIGeneration.objects.create(workspace=workspace, user=medical_user, study=study,
            kind="extraction", fingerprint="e" * 64, status="validated",
            source_hash=extraction_source_hash(study),
            result={"assignments": assignments, "clarifications": []})
        route = review(workspace, medical_user, extracted.pk, assignments)
        self.assertEqual(route.status, Route.Status.DRAFT)
        confirm_route(workspace, route.pk, medical_user)
        steps = list(route.steps.order_by("sequence"))
        self.assertEqual(len(steps), 2)

        def instant(day, hour=10):
            return timezone.make_aware(datetime(2026, 12, day, hour))

        for n, (step, visit) in enumerate(zip(steps, (instant(6), instant(14))), 1):
            record_synthetic_appointment_event(workspace, medical_user, {
                "event_uid": f"doctor-booked-{n}", "appointment_uid": f"doctor-appointment-{n}",
                "patient_id": patient.pk, "step_id": step.pk, "service_id": step.service_id,
                "state": "scheduled", "booking_actor": "doctor",
                "starts_at": visit, "observed_at": instant(4, 8 + n),
            })
        states = {row["step_id"]: row["state"] for row in reconcile_route_appointments(workspace, route.pk)["steps"]}
        self.assertEqual(states, {steps[0].pk: "scheduled", steps[1].pk: "scheduled"})
        with self.assertRaises(DomainError):
            complete_step(workspace, steps[0].pk, medical_user)
        monitor_route(workspace, route.pk)
        self.assertFalse(route.tasks.filter(status=Task.Status.OPEN).exists())

        workspace.demo_date = date(2026, 12, 6)
        workspace.save(update_fields=["demo_date"])
        record_synthetic_appointment_event(workspace, medical_user, {
            "event_uid": "doctor-confirmed-missed", "appointment_uid": "doctor-appointment-1",
            "patient_id": patient.pk, "step_id": steps[0].pk, "service_id": steps[0].service_id,
            "state": "missed", "booking_actor": "doctor",
            "observed_at": timezone.now() - timedelta(seconds=1),
        })
        self.assertEqual(reconcile_route_appointments(workspace, route.pk)["steps"][0]["state"], "missed")
        self.assertEqual(route.tasks.filter(kind=Task.Kind.FOLLOW_UP, status=Task.Status.OPEN).count(), 1)
        monitor_route(workspace, route.pk)
        self.assertEqual(route.tasks.filter(kind=Task.Kind.FOLLOW_UP, status=Task.Status.OPEN).count(), 1)

        # Front desk identity confirmation is a browser gate; this backend
        # command records only the employee's explicit organisational outcome.
        saved = save_contact(workspace, route.pk, ContactResult.Outcome.REACHED, "", None, front_desk)
        self.assertEqual(saved.outcome, ContactResult.Outcome.REACHED)
        free = ScheduleSlot.objects.filter(workspace=workspace, service_id=steps[0].service_id,
            starts_at__date=date(2026, 12, 7), status=ScheduleSlot.Status.FREE).first()
        self.assertIsNotNone(free)
        booked = book_slot(workspace, steps[0].pk, free.pk, front_desk, "release-rebooking")
        self.assertEqual(Appointment.objects.get(pk=booked["appointment_id"]).status,
            Appointment.Status.SCHEDULED)
        self.assertFalse(route.tasks.filter(kind=Task.Kind.FOLLOW_UP, status=Task.Status.OPEN).exists())
        self.assertEqual(organisational_snapshot(workspace)["restored_appointments"], 1)

        # A future booking must not be silently treated as a completed visit.
        with self.assertRaises(DomainError):
            complete_step(workspace, steps[0].pk, medical_user)
        workspace.demo_date = date(2026, 12, 8)
        workspace.save(update_fields=["demo_date"])
        complete_step(workspace, steps[0].pk, medical_user)
        route.refresh_from_db()
        self.assertEqual(route.status, Route.Status.ACTIVE)
        workspace.demo_date = date(2026, 12, 14)
        workspace.save(update_fields=["demo_date"])
        record_synthetic_appointment_event(workspace, medical_user, {
            "event_uid": "doctor-second-attended", "appointment_uid": "doctor-appointment-2",
            "patient_id": patient.pk, "step_id": steps[1].pk, "service_id": steps[1].service_id,
            "state": "attended", "booking_actor": "doctor",
            "observed_at": timezone.now(),
        })
        self.assertEqual(reconcile_route_appointments(workspace, route.pk)["steps"][1]["state"],
            "attendance_unconfirmed")
        complete_step(workspace, steps[1].pk, medical_user)
        route.refresh_from_db()
        self.assertEqual(route.status, Route.Status.COMPLETED)
        snapshot = organisational_snapshot(workspace)
        self.assertEqual(snapshot["restored_appointments"], 1)
        self.assertEqual(snapshot["restored_routes"], 1)
        self.assertGreaterEqual(snapshot["contact_outcomes"][ContactResult.Outcome.REACHED], 1)
