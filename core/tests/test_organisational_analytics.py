"""Operational metrics use only current workspace facts and never imply revenue."""

from datetime import timedelta

from django.test import TestCase
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from core.demo import create_demo_workspace
from core.models import (Appointment, AppointmentFeedEvent, ContactResult, Membership, Route,
                         RouteStep, ScheduleSlot, ServicePrice, Workspace)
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
        self.assertEqual(client.get("/api/admin/analytics/?period=7").data["finance"]["days"], 7)
        self.assertEqual(client.get("/api/admin/analytics/?period=12").status_code, 400)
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


class FinancialAnalyticsTests(TestCase):
    def setUp(self):
        self.workspace = create_demo_workspace()
        self.route = Route.objects.get(workspace=self.workspace, patient__code="P003")
        self.step = self.route.steps.get()
        self.now = timezone.now()

    def event(self, uid, state, days, step=None):
        AppointmentFeedEvent.objects.create(
            workspace=self.workspace, patient=self.route.patient, service=self.step.service,
            step=step or self.step, appointment_uid=uid, event_uid=f"{uid}-{state}-{days}",
            state=state, observed_at=self.now - timedelta(days=days))

    def snapshot(self, days=None):
        return organisational_snapshot(self.workspace, days=days)["finance"]

    def second_step(self, predecessors):
        return RouteStep.objects.create(
            workspace=self.workspace, route=self.route, service=self.step.service,
            sequence=self.step.sequence + 1, title="Контрольный этап",
            predecessor_sequences=predecessors, due_date=self.workspace.working_date - timedelta(days=1))

    def test_overdue_unbooked_risk_until_booking_only_once(self):
        self.step.due_date = self.workspace.working_date
        self.step.save(update_fields=["due_date"])
        base = self.snapshot()
        self.step.due_date -= timedelta(days=1)
        self.step.save(update_fields=["due_date"])
        result = self.snapshot()
        self.assertEqual(result["risk_count"], base["risk_count"] + 1)
        self.assertEqual(float(result["at_risk"]) - float(base["at_risk"]), 1800)
        self.event("old", "missed", 2)
        self.assertEqual(self.snapshot()["at_risk"], result["at_risk"])
        self.event("new", "scheduled", 1)
        self.assertEqual(self.snapshot()["at_risk"], base["at_risk"])

    def test_blocked_optional_and_cancelled_steps_are_excluded(self):
        base = self.snapshot()["risk_count"]
        second = self.second_step([self.step.sequence])
        self.event("lost", "cancelled", 3, second)
        self.assertEqual(self.snapshot()["risk_count"], base)
        self.step.status = RouteStep.Status.COMPLETED
        self.step.save(update_fields=["status"])
        self.assertEqual(self.snapshot()["risk_count"], base + 1)
        second.required = False
        second.save(update_fields=["required"])
        self.assertEqual(self.snapshot()["risk_count"], base)
        second.required = True
        second.status = RouteStep.Status.CANCELLED
        second.save(update_fields=["required", "status"])
        self.assertEqual(self.snapshot()["risk_count"], base)

    def test_route_contact_must_have_one_unambiguous_recovery_window(self):
        second = self.second_step([])
        self.event("first", "missed", 6)
        self.event("second", "missed", 5, second)
        contact = ContactResult.objects.create(workspace=self.workspace, route=self.route, outcome="reached")
        ContactResult.objects.filter(pk=contact.pk).update(created_at=self.now - timedelta(days=4))
        self.event("first-new", "scheduled", 3)
        self.assertEqual(self.snapshot()["funnel"]["contacted"], 0)
        ContactResult.objects.create(workspace=self.workspace, route=self.route, outcome="reached")
        result = organisational_snapshot(self.workspace)
        self.assertEqual(result["contact_outcomes"]["reached"], 2)
        self.assertEqual(result["finance"]["funnel"]["contacted"], 1)
        self.assertEqual(result["finance"]["funnel"]["booked"], 0)

    def test_demo_risk_then_recovery_and_duplicate_confirmation(self):
        base = self.snapshot()
        self.assertTrue(base["synthetic"])
        self.event("old", "missed", 5)
        loss = self.snapshot()
        self.assertEqual(loss["risk_count"], base["risk_count"] + 1)
        self.assertEqual(loss["unpriced_risk"], 0)
        self.assertGreater(float(loss["at_risk"]), float(base["at_risk"]))
        contact = ContactResult.objects.create(workspace=self.workspace, route=self.route, outcome="reached")
        ContactResult.objects.filter(pk=contact.pk).update(created_at=self.now - timedelta(days=4))
        self.event("new", "scheduled", 3)
        booked = self.snapshot()
        self.assertEqual(booked["at_risk"], base["at_risk"])
        self.assertEqual(booked["attended"], 0)
        self.event("new", "attended", 2)
        self.event("new", "attended", 1)
        result = self.snapshot(7)
        self.assertEqual(result["funnel"], dict(detected=base["funnel"]["detected"] + 1,
                                                contacted=1, booked=1, attended=1))
        self.assertEqual(result["attended"], 1)
        self.assertEqual(sum(row["attended"] for row in result["trend"]), 1)

    def test_dated_price_and_independent_period_totals(self):
        self.workspace.kind = Workspace.Kind.PERSISTENT
        self.workspace.save(update_fields=["kind"])
        self.event("old", "cancelled", 10)
        self.event("new", "scheduled", 9)
        self.event("new", "attended", 2)
        self.assertEqual(self.snapshot()["unpriced_visits"], 1)
        self.assertEqual(sum(row["unpriced"] for row in self.snapshot()["trend"]), 1)
        for days, price in [(3, "1500.55"), (1, "2600.00")]:
            ServicePrice.objects.create(service=self.step.service,
                valid_from=timezone.localdate(self.now) - timedelta(days=days), amount=price)
        result = organisational_snapshot(self.workspace, days=7)
        self.assertEqual(result["restored_appointments"], 0)
        self.assertEqual(result["finance"]["visit_value"], "1500.55")
        self.assertEqual(result["finance"]["unpriced_visits"], 0)
        self.assertEqual(self.snapshot(30)["funnel"]["booked"], 0)
        self.assertEqual(organisational_snapshot(self.workspace, days=30)["restored_appointments"], 1)

    def test_correction_is_not_a_return(self):
        base = self.snapshot()
        self.event("same", "missed", 2)
        self.event("same", "attended", 1)
        self.assertEqual(self.snapshot()["attended"], 0)
        self.assertEqual(self.snapshot()["risk_count"], base["risk_count"])

    def test_explicit_reschedule_without_successful_contact(self):
        self.event("same", "missed", 4)
        contact = ContactResult.objects.create(workspace=self.workspace, route=self.route, outcome="no_answer")
        ContactResult.objects.filter(pk=contact.pk).update(created_at=self.now - timedelta(days=3))
        self.event("same", "rescheduled", 2)
        self.event("same", "attended", 1)
        result = organisational_snapshot(self.workspace)
        self.assertEqual(result["restored_appointments"], 1)
        self.assertEqual(result["finance"]["attended"], 1)
        self.assertEqual(result["finance"]["funnel"]["contacted"], 0)
