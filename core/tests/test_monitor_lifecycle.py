from datetime import date, timedelta
from django.test import TestCase
from core.ai_monitor import monitor_route
from core.models import Workspace, Patient, Study, Service, Route, RouteStep, Task, ContactResult
from core.services import priority_info, save_contact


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
