from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.core.management.base import CommandError
from django.test import TestCase
from openpyxl import Workbook

from core.ai_monitor import monitor_route
from core.courses import FIELDS, course_board
from core.demo import create_demo_workspace
from core.demo_exchange import import_demo_rows
from core.exceptions import DomainError
from core.management.commands.import_demo_exchange import read_rows
from core.models import CoursePlan, Membership, Route, Task, Workspace
from core.services import book_slot, complete_step, save_contact

SAMPLE = Path(__file__).resolve().parents[2] / "docs/nexima-exchange/courses.csv"


class CourseTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.space = create_demo_workspace()
        cls.rows = read_rows(SAMPLE, "courses")
        for role in ("admin", "front_desk", "manager"):
            user = get_user_model().objects.create_user(role)
            Membership.objects.create(workspace=cls.space, user=user, role=role)
            setattr(cls, role, user)

    def load(self, rows=None, apply=True):
        return import_demo_rows(self.space, self.admin, "courses", rows or self.rows, apply=apply)

    def first(self):
        self.load()
        return CoursePlan.objects.get(workspace=self.space, source_uid="DEMO-COURSE-01").route

    def snapshot(self, route):
        return next(x for x in course_board(self.space)["rows"] if x["id"] == route.pk)

    def test_preview_atomic_validation_replay_and_xlsx(self):
        with TemporaryDirectory() as folder:
            book = Workbook()
            book.active.append(FIELDS)
            for row in self.rows:
                book.active.append(list(row.values()))
            path = Path(folder) / "courses.xlsx"
            book.save(path)
            self.assertEqual(self.load(read_rows(path, "courses"), False)["new"], 5)
        bad = dict(self.rows[1], completed_days="0")
        self.assertTrue(self.load([self.rows[0], bad])["errors"])
        self.assertFalse(CoursePlan.objects.exists())
        self.assertEqual(self.load()["written"], 5)
        self.assertEqual(self.load()["duplicates"], 5)
        self.assertTrue(self.load([dict(self.rows[0], completed_days="-6")])["errors"])
        self.assertEqual(CoursePlan.objects.count(), 5)

    def test_groups_and_roles(self):
        self.load()
        url = "/api/admin/courses/"
        self.assertNotEqual(self.client.get(url).status_code, 200)
        self.client.force_login(self.front_desk)
        before = Task.objects.count()
        data = self.client.get(url).json()
        self.assertEqual(data["counts"], dict(paused=1, start=1, review=1, hold=1, done=1))
        self.assertEqual((data["confirmed"], data["planned"]), (7, 17))
        self.assertNotIn("conclusion", str(data))
        self.client.force_login(self.manager)
        summary = self.client.get(url).json()
        self.assertNotIn("rows", summary)
        self.assertEqual(summary["counts"], data["counts"])
        self.assertEqual(before, Task.objects.count())
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(url).status_code, 403)
        with self.assertRaises(DomainError):
            import_demo_rows(self.space, self.front_desk, "courses", self.rows, apply=True)
        other = create_demo_workspace()
        self.assertEqual(course_board(other)["courses"], 0)
        self.space.kind = Workspace.Kind.PERSISTENT
        self.space.save()
        self.client.force_login(self.front_desk)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_document_mapping_and_unmatched_log(self):
        source = SAMPLE.with_name("course-example.html")
        rows = read_rows(source, "courses")
        self.assertEqual(rows, self.rows[:1])
        self.assertEqual(self.load(rows)["written"], 1)
        self.assertEqual(self.load(rows)["duplicates"], 1)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "wrong.html"
            for old, new in [("P001", "P004"), ("<td>1</td>", "<td>2</td>"),
                             ("synthetic-course-v1", "unknown"), ("Выполнено", "Неизвестно")]:
                path.write_text(source.read_text("utf8").replace(old, new, 1), "utf8")
                with self.assertRaises(CommandError):
                    read_rows(path, "courses")

    def test_booking_does_not_count_as_attendance(self):
        route = self.first()
        step = route.steps.get(sequence=3)
        slot = self.space.slots.filter(service=step.service, status="free",
            starts_at__date=self.space.demo_date+timedelta(days=1)).first()
        monitor_route(self.space, route.pk)
        self.assertEqual(route.tasks.filter(status="open").count(), 1)
        book_slot(self.space, step.pk, slot.pk, self.front_desk)
        row = self.snapshot(route)
        self.assertEqual((row["group"], row["done"], row["tasks"]), ("booked", 2, 0))
        with self.assertRaises(DomainError):
            complete_step(self.space, step.pk, self.admin)
        self.space.demo_date += timedelta(days=2)
        self.space.save()
        self.assertEqual(self.snapshot(route)["group"], "review")
        complete_step(self.space, step.pk, self.admin)
        complete_step(self.space, step.pk, self.admin)
        self.assertEqual(self.snapshot(route)["done"], 3)
        self.assertEqual(self.snapshot(route)["group"], "hold")

    def test_refusal_and_callback(self):
        route = self.first()
        save_contact(self.space, route.pk, "callback", "", (self.space.reference_now()+
                     timedelta(days=1)).isoformat(), self.front_desk)
        self.assertEqual(self.snapshot(route)["group"], "hold")
        self.assertEqual(route.tasks.filter(status="open").count(), 1)
        save_contact(self.space, route.pk, "refused_visit", "", None, self.front_desk)
        self.assertEqual(self.snapshot(route)["group"], "hold")
        self.assertFalse(route.tasks.filter(status="open", kind="follow_up").exists())
        self.assertEqual(self.snapshot(route)["done"], 2)

    def test_booking_review_does_not_follow_guest_into_next_session(self):
        route = self.first()
        save_contact(self.space, route.pk, "already_booked", "", None, self.front_desk)
        self.assertEqual(self.snapshot(route)["group"], "review")
        step = route.steps.get(sequence=3)
        slot = self.space.slots.filter(service=step.service, status="free",
            starts_at__date=self.space.demo_date + timedelta(days=1)).first()
        book_slot(self.space, step.pk, slot.pk, self.front_desk)
        self.assertEqual(self.snapshot(route)["tasks"], 0)
        self.space.demo_date += timedelta(days=5)
        self.space.save()
        complete_step(self.space, step.pk, self.admin)
        row = self.snapshot(route)
        self.assertEqual((row["group"], row["done"], row["tasks"]), ("paused", 3, 1))
        self.assertTrue(route.contacts.filter(outcome="already_booked").exists())

    def test_completed_course_finishes_followup_without_counting_a_call_as_a_visit(self):
        route = self.first()
        save_contact(self.space, route.pk, "callback", "",
                     (self.space.reference_now() + timedelta(days=1)).isoformat(), self.front_desk)
        self.assertEqual(self.snapshot(route)["done"], 2)
        for step in route.steps.filter(status="pending").order_by("sequence"):
            complete_step(self.space, step.pk, self.admin)
        monitor_route(self.space, route.pk)
        row = self.snapshot(route)
        self.assertEqual((row["group"], row["done"], row["tasks"]), ("done", 5, 0))

    def test_parallel_courses_and_cancelled_route(self):
        self.load([self.rows[0],dict(self.rows[0],course_uid="DEMO-COURSE-99")])
        data = course_board(self.space)
        self.assertEqual((data["guests"], data["courses"]), (1, 2))
        Route.objects.filter(workspace=self.space, pk=data["rows"][0]["id"]).update(status="cancelled")
        self.assertEqual(course_board(self.space)["courses"], 1)
