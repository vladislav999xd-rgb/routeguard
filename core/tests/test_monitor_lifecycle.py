from datetime import date, timedelta
from unittest.mock import patch
from django.test import TestCase
from core.ai_monitor import monitor_route
from core.models import Workspace, Patient, Study, Service, Route, RouteStep, Task, ContactResult
from core.services import assign_route, audit, complete_step, executable_steps, priority_info, save_contact
from core.exceptions import DomainError


class MonitorLifecycleTests(TestCase):
    def setUp(self):
        self.workspace = Workspace.objects.create(name="Synthetic monitor", kind="demo", demo_date=date(2026, 12, 4))
        patient = Patient.objects.create(workspace=self.workspace, code="SYN", full_name="Синтетический Пациент", birth_date=date(1990, 1, 1))
        study = Study.objects.create(workspace=self.workspace, patient=patient, uid="SYN", study_type="Synthetic", study_date=self.workspace.demo_date, conclusion="Synthetic")
        service = Service.objects.create(workspace=self.workspace, name="Synthetic")
        self.route = Route.objects.create(workspace=self.workspace, patient=patient, study=study, status="active", due_date=date(2026, 12, 30))
        self.step = RouteStep.objects.create(workspace=self.workspace, route=self.route, service=service, sequence=1, title="Early intermediate", due_date=date(2026, 12, 3), predecessor_sequences=[])

    def test_priority_uses_overdue_intermediate_not_route_end(self):
        result = priority_info(self.route)
        self.assertEqual(result["score"], 100)
        self.assertIn(self.step.title, result["reason"])

    def test_persistent_clock_ignores_seed_date_and_demo_stays_frozen(self):
        with patch("django.utils.timezone.localdate", return_value=date(2026, 12, 15)):
            self.assertEqual(self.workspace.working_date, date(2026, 12, 4))
            self.workspace.kind = Workspace.Kind.PERSISTENT
            self.assertEqual(self.workspace.working_date, date(2026, 12, 15))
            audit(self.workspace, self.route, "test_date", "Synthetic", "Test")
            self.assertEqual(self.route.events.get().demo_date, self.workspace.working_date)

    def test_parallel_reviews_with_identical_titles_resolve_independently(self):
        other = RouteStep.objects.create(workspace=self.workspace, route=self.route, service=self.step.service,
            sequence=2, title=self.step.title, due_date=self.step.due_date, predecessor_sequences=[])
        events = monitor_route(self.workspace, self.route.pk)
        self.assertEqual(len({event["task_id"] for event in events}), 2)
        complete_step(self.workspace, other.pk, None)
        self.assertEqual(self.route.tasks.get(status="open").pk, events[0]["task_id"])
        self.assertEqual(monitor_route(self.workspace, self.route.pk), [])

    def test_missing_proof_blocks_dependent_step_until_documented(self):
        self.step.status = "completed"
        self.step.confirmation_required = True
        self.step.save()
        later = RouteStep.objects.create(workspace=self.workspace, route=self.route, service=self.step.service,
            sequence=2, title="Dependent", due_date=self.step.due_date, predecessor_sequences=[1])
        self.assertEqual(executable_steps(self.route), [])
        self.assertEqual([e["reason"] for e in monitor_route(self.workspace, self.route.pk)], ["no_document"])
        with self.assertRaises(DomainError):
            complete_step(self.workspace, later.pk, None)
        self.step.documents.create(workspace=self.workspace, label="Synthetic proof")
        self.assertEqual(executable_steps(self.route), [later])
        self.assertEqual([e["reason"] for e in monitor_route(self.workspace, self.route.pk)], ["overdue"])
        self.assertEqual(self.route.tasks.filter(status="open").count(), 1)

    def test_unreachable_handoff_follows_owner_and_closes_on_contact(self):
        employee = self.workspace.employees.create(full_name="Synthetic coordinator")
        for _ in range(2):
            save_contact(self.workspace, self.route.pk, "no_answer", "", None, None)
        assign_route(self.workspace, self.route.pk, employee, None)
        handoff = self.route.tasks.get(status="open", title__contains="неудачной связи")
        self.assertEqual(handoff.assignee, employee)
        save_contact(self.workspace, self.route.pk, "reached", "", None, None)
        handoff.refresh_from_db()
        self.assertEqual(handoff.status, "done")
        self.assertTrue(self.route.tasks.filter(status="open", title__contains="истёк").exists())

    def test_parallel_earliest_executable_step(self):
        self.step.due_date = date(2026, 12, 20)
        self.step.save()
        parallel = RouteStep.objects.create(workspace=self.workspace, route=self.route, service=self.step.service, sequence=2, title="Parallel early", due_date=date(2026, 12, 3), predecessor_sequences=[])
        self.assertIn(parallel.title, priority_info(self.route)["reason"])
        parallel.predecessor_sequences = [1]
        parallel.save()
        self.assertEqual(priority_info(self.route)["score"], 20)

    def test_resolved_problem_closes_task_and_recurrence_creates_new_episode(self):
        first = monitor_route(self.workspace, self.route.pk)[0]
        self.step.status = "completed"
        self.step.save()
        monitor_route(self.workspace, self.route.pk)
        self.assertEqual(Task.objects.get(pk=first["task_id"]).status, "done")
        self.step.status = "pending"
        self.step.save()
        again = monitor_route(self.workspace, self.route.pk)[0]
        self.assertNotEqual(first["task_id"], again["task_id"])
        self.assertEqual(monitor_route(self.workspace, self.route.pk), [])

    def test_existing_callback_is_reused_and_closed_after_contact(self):
        self.step.status = "completed"
        self.step.save()
        now = self.workspace.reference_now()
        ContactResult.objects.create(workspace=self.workspace, route=self.route, outcome="callback", callback_at=now - timedelta(minutes=5))
        task = Task.objects.create(workspace=self.workspace, route=self.route, kind="callback", title="Existing callback", due_at=now)
        result = monitor_route(self.workspace, self.route.pk)
        self.assertEqual(result[0]["task_id"], task.pk)
        self.assertEqual(self.route.tasks.filter(kind="callback").count(), 1)
        save_contact(self.workspace, self.route.pk, "reached", "", None, None)
        task.refresh_from_db()
        self.assertEqual(task.status, "done")

    def test_cancelled_route_resolves_automatic_tasks(self):
        task_id = monitor_route(self.workspace, self.route.pk)[0]["task_id"]
        self.route.status = "cancelled"
        self.route.save()
        monitor_route(self.workspace, self.route.pk)
        self.assertEqual(Task.objects.get(pk=task_id).status, "done")

    def test_rescheduled_callback_stays_open_without_duplicate(self):
        self.step.status = "completed"
        self.step.save()
        now = self.workspace.reference_now()
        ContactResult.objects.create(workspace=self.workspace, route=self.route, outcome="callback", callback_at=now - timedelta(minutes=5))
        task_id = monitor_route(self.workspace, self.route.pk)[0]["task_id"]
        save_contact(self.workspace, self.route.pk, "callback", "", (now + timedelta(days=1)).isoformat(), None)
        self.assertEqual(Task.objects.get(pk=task_id).status, "open")
        self.assertEqual(self.route.tasks.filter(kind="callback", status="open").count(), 1)
