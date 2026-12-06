"""Operational metrics use only current workspace facts and never imply revenue."""

from datetime import timedelta

from django.test import TestCase
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from core.demo import create_demo_workspace
from core.models import Appointment, AppointmentFeedEvent, ContactResult, Membership, Route, RouteStep, ScheduleSlot
from core.organisational_analytics import organisational_snapshot


class OrganisationalAnalyticsTests(TestCase):
    def test_snapshot_is_workspace_scoped_and_explains_each_metric(self):
        first = create_demo_workspace()
        first_result = organisational_snapshot(first)
        self.assertIn("unfinished_routes", first_result)
        self.assertIn("overdue_routes", first_result)
        self.assertIn("restored_appointments", first_result)
        self.assertIn("restored_routes", first_result)
        self.assertEqual(len(first_result["definitions"]), 6)
        self.assertNotIn("revenue", str(first_result).lower())
        second = create_demo_workspace()
        route = Route.objects.filter(workspace=second).first()
        ContactResult.objects.create(workspace=second, route=route, outcome=ContactResult.Outcome.NO_ANSWER)
        self.assertEqual(organisational_snapshot(first), first_result)
        self.assertNotEqual(organisational_snapshot(second)["contact_outcomes"], first_result["contact_outcomes"])

    def test_manager_can_view_aggregates_but_front_desk_cannot(self):
        workspace = create_demo_workspace()
        manager = get_user_model().objects.create_user("workflow-manager")
        coordinator = get_user_model().objects.create_user("workflow-front-desk")
        Membership.objects.create(workspace=workspace, user=manager, role=Membership.Role.MANAGER)
        Membership.objects.create(workspace=workspace, user=coordinator, role=Membership.Role.FRONT_DESK)
        client = APIClient()
        client.force_authenticate(manager)
        response = client.get("/api/admin/analytics/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["as_of"], workspace.demo_date.isoformat())
        self.assertNotIn("patient", str(response.data).lower())
        client.force_authenticate(coordinator)
        self.assertEqual(client.get("/api/admin/analytics/").status_code, 403)

    def test_synthetic_missed_visit_then_local_rebooking_counts_one_recovery(self):
        workspace = create_demo_workspace()
        route = Route.objects.get(workspace=workspace, patient__code="P003")
        step = route.steps.get()
        now = timezone.now()
        for event_uid, state, observed_at in (
            ("doctor-missed", AppointmentFeedEvent.State.MISSED, now - timedelta(minutes=2)),
            ("same-booking-correction", AppointmentFeedEvent.State.ATTENDED, now - timedelta(minutes=1)),
        ):
            AppointmentFeedEvent.objects.create(workspace=workspace, event_uid=event_uid,
                appointment_uid="doctor-booking", patient=route.patient, step=step,
                service=step.service, state=state, booking_actor=AppointmentFeedEvent.BookingActor.DOCTOR,
                observed_at=observed_at)
        baseline = organisational_snapshot(workspace)
        self.assertEqual(baseline["restored_appointments"], 0)
        slot = ScheduleSlot.objects.filter(workspace=workspace, service=step.service,
            status=ScheduleSlot.Status.FREE, starts_at__gt=now).first()
        self.assertIsNotNone(slot)
        Appointment.objects.create(workspace=workspace, step=step, slot=slot)
        recovered = organisational_snapshot(workspace)
        self.assertEqual(recovered["restored_appointments"], 1)
        self.assertEqual(recovered["restored_routes"], 0)
        step.status = RouteStep.Status.COMPLETED
        step.save(update_fields=["status"])
        route.status = Route.Status.COMPLETED
        route.save(update_fields=["status"])
        done = organisational_snapshot(workspace)
        self.assertEqual(done["restored_appointments"], 1)
        self.assertEqual(done["restored_routes"], 1)
