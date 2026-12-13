"""Synthetic transport, preview, scoped mapping and read-only reconciliation."""
import json
from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone
from openpyxl import Workbook

from core.appointment_sync import reconcile_route_appointments
from core.communication_ai import build_communication_context, next_action
from core.demo import create_demo_workspace
from core.demo_exchange import import_demo_rows
from core.exceptions import DomainError
from core.management.commands.import_demo_exchange import read_rows
from core.models import AppointmentFeedEvent, Membership, Route, ServicePrice, Workspace
from core.organisational_analytics import organisational_snapshot

SAMPLES = Path(__file__).resolve().parents[2] / "docs" / "nexima-exchange"


class ExchangeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.space = create_demo_workspace()
        cls.user = get_user_model().objects.create_user("demo-importer")
        Membership.objects.create(workspace=cls.space, user=cls.user, role=Membership.Role.ADMIN)
        cls.route = Route.objects.get(workspace=cls.space, patient__code="P003")
        cls.events = read_rows(SAMPLES / "events.csv", "events")

    def run_file(self, kind, file, *args, stderr=None):
        output = StringIO()
        call_command("import_demo_exchange", kind, str(SAMPLES / file), "--workspace", str(self.space.pk),
                     "--user", self.user.username, *args, stdout=output, stderr=stderr or StringIO())
        return json.loads(output.getvalue())

    def test_preview_mapping_idempotency_and_reconciliation(self):
        with patch("core.services.monitor_after_write") as monitor:
            self.assertEqual(self.run_file("events", "events.csv")["new"], 2)
            monitor.assert_not_called()
        self.assertFalse(AppointmentFeedEvent.objects.exists())
        self.assertEqual(self.run_file("events", "events.xlsx", "--apply")["written"], 2)
        again = self.run_file("events", "mapped-events.csv", "--mapping", str(SAMPLES / "mapping.json"), "--apply")
        self.assertEqual(again["duplicates"], 2)
        self.assertEqual(AppointmentFeedEvent.objects.count(), 2)
        state = reconcile_route_appointments(self.space, self.route.pk)["steps"][0]["state"]
        self.assertEqual(state, "attendance_unconfirmed")
        self.assertNotEqual(self.route.steps.get().status, "completed")
        context = build_communication_context(self.route)
        self.assertIn("подтверждение", context["next_action"])
        self.assertEqual(context["available_slots"], [])

    def test_invalid_batch_rolls_back_and_logs_only_row_and_reason(self):
        rows = [self.events[0], {**self.events[1], "state": "SECRET-FIELD"}]
        log = StringIO()
        with patch("core.management.commands.import_demo_exchange.read_rows", return_value=rows):
            with self.assertRaises(CommandError):
                self.run_file("events", "events.csv", "--apply", stderr=log)
        self.assertIn('"row": 3', log.getvalue())
        self.assertNotIn("SECRET-FIELD", log.getvalue())
        self.assertFalse(AppointmentFeedEvent.objects.exists())

    def test_write_failure_rolls_back_even_after_first_event(self):
        with patch("core.services.monitor_after_write", side_effect=[None, DomainError("Остановка")]):
            with self.assertRaises(DomainError):
                import_demo_rows(self.space, self.user, "events", self.events, apply=True)
        self.assertFalse(AppointmentFeedEvent.objects.filter(workspace=self.space).exists())

    def test_duplicate_in_batch_and_conflicting_replay(self):
        row = self.events[0]
        result = import_demo_rows(self.space, self.user, "events", [row, row], apply=True)
        self.assertEqual((result["duplicates"], result["written"]), (1, 1))
        for change in ({"state": "cancelled"}, {"event_uid": "DEMO-SAME-TIME"},
                       {"appointment_uid": "DEMO-CONFLICT"}):
            conflict = import_demo_rows(self.space, self.user, "events", [{**row, **change}], apply=True)
            self.assertEqual(conflict["errors"][0]["row"], 2)
        self.assertEqual(AppointmentFeedEvent.objects.count(), 1)

    def test_conflicts_and_invalid_identifiers(self):
        for change in ({"event_uid": "DEMO-E001"}, {"patient_code": "P004"},
                       {"assignment_uid": "DEMO-OTHER"}, {"service_name": "Повторный приём"},
                       {"observed_at": "2026-01-15T11:00:00"}, {"step_sequence": "99"}):
            with self.subTest(change=change):
                result = import_demo_rows(self.space, self.user, "events",
                                          [self.events[0], {**self.events[1], **change}], apply=True)
                self.assertEqual(result["errors"][0]["row"], 3)
                self.assertFalse(AppointmentFeedEvent.objects.exists())

    def test_dated_prices_affect_demo_analytics_without_repricing_history(self):
        self.assertEqual(self.run_file("prices", "prices.xlsx", "--apply")["written"], 3)
        self.assertEqual(self.run_file("prices", "prices.csv", "--apply")["duplicates"], 3)
        self.run_file("events", "events.csv", "--apply")
        missing = {**self.events[0], "event_uid": "DEMO-E000", "appointment_uid": "DEMO-B000",
                   "state": "missed", "starts_at": "", "observed_at": "2026-01-11T09:00:00+05:00"}
        import_demo_rows(self.space, self.user, "events", [missing], apply=True)
        self.assertEqual(organisational_snapshot(self.space)["finance"]["visit_value"], "1750.50")
        for value in ("999", "-1", "NaN", "1.111"):
            row = {**read_rows(SAMPLES / "prices.csv", "prices")[0], "amount": value}
            self.assertTrue(import_demo_rows(self.space, self.user, "prices", [row], apply=True)["errors"])
        self.assertEqual(ServicePrice.objects.count(), 3)

    def test_non_admin_expired_and_persistent_denied(self):
        other = get_user_model().objects.create_user("demo-other")
        with self.assertRaises(DomainError):
            import_demo_rows(self.space, other, "events", self.events)
        for attrs in (dict(kind=Workspace.Kind.PERSISTENT),
                      dict(kind=Workspace.Kind.DEMO, expires_at=timezone.now() - timedelta(minutes=1))):
            Workspace.objects.filter(pk=self.space.pk).update(**attrs)
            with self.assertRaises(CommandError):
                self.run_file("prices", "prices.csv", "--apply")
        self.assertFalse(ServicePrice.objects.exists())

    def test_formula_rejected(self):
        with TemporaryDirectory() as folder:
            book = Workbook()
            book.active.append(["service_name", "valid_from", "amount"])
            book.active.append(["DEMO", "2026-01-01", "=1+2"])
            path = Path(folder) / "prices.xlsx"
            book.save(path)
            with self.assertRaises(CommandError):
                read_rows(path, "prices")

    def test_conflict_even_on_non_executable_step(self):
        for state, phrase in (("dependency_conflict", "последовательность"),
                              ("out_of_window", "интервала"), ("medical_review", "медицинскую"),
                              ("attendance_unconfirmed", "подтверждение")):
            item = dict(step_id=self.route.steps.get().pk, state=state, source="synthetic",
                        starts_at=None, booking_actor="doctor")
            with patch("core.appointment_sync.reconcile_route_appointments", return_value={"steps": [item]}), \
                    patch("core.communication_ai.executable_steps", return_value=[]):
                context = build_communication_context(self.route)
                self.assertIn(phrase, next_action(context, "reschedule_requested"))
                self.assertEqual(context["available_slots"], [])
