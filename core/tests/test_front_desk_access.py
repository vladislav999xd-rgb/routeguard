"""Server side coordinator access checks with synthetic clinical sentinels."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from core.clinical_models import MedicalReviewer
from core.demo import create_demo_workspace
from core.models import AuditEvent, Comment, ContactResult, Document, Membership, Route, Study, Task, Workspace
from core.services import priority_info


SENTINEL = "SYNTHETIC_CLINICAL_SECRET_2_1"


class FrontDeskAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.workspace = create_demo_workspace()
        cls.other = create_demo_workspace()
        cls.user = get_user_model().objects.create_user("front-desk-test", password="test-only-private-password")
        Membership.objects.create(workspace=cls.workspace, user=cls.user, role="front_desk")
        cls.route = Route.objects.filter(workspace=cls.workspace).select_related("study").first()
        cls.route.study.conclusion = SENTINEL
        cls.route.study.study_type = SENTINEL
        cls.route.study.save(update_fields=["conclusion", "study_type"])
        cls.route.return_reason = SENTINEL
        cls.route.save(update_fields=["return_reason"])
        step = cls.route.steps.first()
        step.title = SENTINEL
        step.service.name = SENTINEL
        step.service.save(update_fields=["name"])
        step.save(update_fields=["title"])
        Task.objects.create(workspace=cls.workspace, route=cls.route, kind=Task.Kind.CALLBACK,
                            title=SENTINEL, due_at=cls.workspace.reference_now())
        Comment.objects.create(workspace=cls.workspace, route=cls.route, author="Сотрудник", body=SENTINEL)
        ContactResult.objects.create(workspace=cls.workspace, route=cls.route,
                                     outcome=ContactResult.Outcome.CALLBACK, note=SENTINEL)
        AuditEvent.objects.create(workspace=cls.workspace, route=cls.route,
                                  event_type="comment_added", message=SENTINEL, author="Сотрудник",
                                  demo_date=cls.workspace.demo_date)
        cls.document = Document.objects.create(workspace=cls.workspace, step=step,
                                               kind=Document.Kind.RESULT, label=SENTINEL,
                                               synthetic=True, content=SENTINEL.encode(),
                                               file_name="synthetic.txt", content_type="text/plain",
                                               size=len(SENTINEL))

    def client_for(self):
        client = APIClient()
        client.force_authenticate(self.user)
        return client

    def test_all_admin_json_excludes_clinical_sentinel(self):
        client = self.client_for()
        paths = ["/api/admin/dashboard/", "/api/admin/patients/", f"/api/admin/patients/{self.route.patient_id}/",
                 "/api/admin/routes/", f"/api/admin/routes/{self.route.pk}/", "/api/admin/tasks/",
                 "/api/admin/schedule/"]
        for path in paths:
            with self.subTest(path=path):
                response = client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn(SENTINEL, response.content.decode("utf-8"))

    def test_legacy_clinical_reads_and_direct_document_blocked(self):
        client = self.client_for()
        for path in (f"/api/routes/{self.route.pk}/", "/api/routes/", "/api/patients/",
                     "/api/dashboard/", "/api/ai/", "/api/ai/knowledge/"):
            with self.subTest(path=path):
                self.assertEqual(client.get(path).status_code, 403)
        self.assertEqual(client.get(f"/api/documents/{self.document.pk}/content/").status_code, 403)

    def test_cross_workspace_objects_are_not_returned(self):
        other_route = Route.objects.filter(workspace=self.other).first()
        client = self.client_for()
        self.assertEqual(client.get(f"/api/admin/routes/{other_route.pk}/").status_code, 404)
        self.assertEqual(client.get(f"/api/admin/patients/{other_route.patient_id}/").status_code, 404)
        before = ContactResult.objects.filter(route=other_route).count()
        self.assertIn(client.post(f"/api/routes/{other_route.pk}/contact/",
                                  {"outcome": ContactResult.Outcome.NO_ANSWER}).status_code, (403, 404))
        self.assertEqual(ContactResult.objects.filter(route=other_route).count(), before)
        self.assertEqual(client.post(f"/api/steps/{other_route.steps.first().pk}/book/",
                                     {"slot_id": 1}).status_code, 404)
        self.assertEqual(client.post(f"/api/steps/{other_route.steps.first().pk}/no-slot/").status_code, 404)

    def test_clinical_mutations_and_arbitrary_notes_are_denied(self):
        client = self.client_for()
        self.assertEqual(client.post(f"/api/routes/{self.route.pk}/confirm/").status_code, 403)
        self.assertEqual(client.post(f"/api/routes/{self.route.pk}/comments/", {"body": SENTINEL}).status_code, 403)
        self.assertEqual(client.post(f"/api/routes/{self.route.pk}/contact/",
                                     {"outcome": "callback", "note": SENTINEL}).status_code, 403)
        self.assertEqual(client.post(f"/api/ai/study/{self.route.study_id}/extract/").status_code, 403)
        self.assertEqual(client.post(f"/api/steps/{self.route.steps.first().pk}/complete/").status_code, 403)
        self.assertEqual(client.post(f"/api/routes/{self.route.pk}/assign/", {"employee_id": 1}).status_code, 403)
        task = Task.objects.filter(workspace=self.workspace, route=self.route).first()
        self.assertEqual(client.post(f"/api/tasks/{task.pk}/complete/").status_code, 403)

    def test_coordinator_can_register_patient_without_clinical_payload(self):
        response = self.client_for().post("/api/patients/", {"full_name": "Тестовый Пациент",
                                                        "birth_date": "1990-01-01"})
        self.assertEqual(response.status_code, 201)
        self.assertNotIn("birth_date", response.data)
        self.assertNotIn("conclusion", response.data)

    def test_server_side_filters_and_pagination(self):
        client = self.client_for()
        registry = client.get("/api/admin/patients/?page=1&page_size=2&sort=priority")
        self.assertEqual(registry.status_code, 200)
        self.assertEqual(len(registry.data["results"]), 2)
        self.assertGreater(registry.data["count"], 2)
        self.assertIn("facets", registry.data)
        filtered = client.get(f"/api/admin/patients/?search={self.route.patient.code}")
        self.assertEqual(filtered.status_code, 200)
        self.assertTrue(all(row["code"] == self.route.patient.code for row in filtered.data["results"]))
        routes = client.get("/api/admin/routes/?page=1&page_size=2")
        self.assertEqual(routes.status_code, 200)
        self.assertEqual(len(routes.data["results"]), 2)
        tasks = client.get("/api/admin/tasks/?page=1&page_size=2&kind=callback")
        self.assertEqual(tasks.status_code, 200)
        self.assertTrue(all(row["kind"] == "callback" for row in tasks.data["results"]))
        self.assertEqual(client.get("/api/admin/patients/?priority=bogus").status_code, 400)
        self.assertEqual(client.get("/api/admin/schedule/?date=not-a-date").status_code, 400)

    def test_workday_groups_count_routes_and_fetch_first_eight_per_group(self):
        patient = self.route.patient
        today = self.workspace.demo_date

        def extra_route(index, due_date, status=Route.Status.ACTIVE):
            study = Study.objects.create(workspace=self.workspace, patient=patient,
                                         uid=f"workday-priority-{index}", study_type="Синтетическое обследование",
                                         study_date=today, conclusion="Синтетические данные")
            return Route.objects.create(workspace=self.workspace, patient=patient, study=study,
                                        status=status, due_date=due_date)

        urgent = [extra_route(index, today - timedelta(days=1)) for index in range(10)]
        extra_route(10, today + timedelta(days=1))
        extra_route(11, today + timedelta(days=30))
        extra_route(12, today - timedelta(days=1), status=Route.Status.COMPLETED)

        client = self.client_for()
        all_rows = client.get("/api/admin/dashboard/")
        self.assertEqual(all_rows.status_code, 200)
        self.assertEqual(all_rows.data["priority_filter"], "all")
        self.assertEqual(len(all_rows.data["priority_routes"]), 8)
        self.assertGreater(all_rows.data["summary"]["priority_counts"]["high"],
                           all_rows.data["summary"]["patients"])

        groups = {"critical": "high", "high": "high", "medium": "medium", "normal": "low"}
        expected = {key: 0 for key in ("high", "medium", "low")}
        for route in Route.objects.filter(workspace=self.workspace, status__in=[Route.Status.DRAFT, Route.Status.ACTIVE]):
            expected[groups[priority_info(route)["level"]]] += 1
        self.assertEqual(all_rows.data["summary"]["priority_counts"], expected)
        self.assertEqual(all_rows.data["summary"]["attention"], expected["high"])

        for group, levels in (("high", {"critical", "high"}), ("medium", {"medium"}), ("low", {"normal"})):
            response = client.get(f"/api/admin/dashboard/?priority={group}")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data["priority_filter"], group)
            rows = response.data["priority_routes"]
            self.assertEqual(len(rows), min(expected[group], 8))
            self.assertTrue(all(row["priority"]["level"] in levels for row in rows))
            self.assertEqual(len({row["id"] for row in rows}), len(rows))
            self.assertTrue(all(client.get(f"/api/admin/routes/{row['id']}/").status_code == 200 for row in rows))
        self.assertEqual(client.get("/api/admin/dashboard/?priority=bogus").status_code, 400)

        Route.objects.filter(pk=urgent[0].pk).update(status=Route.Status.COMPLETED,
                                                       completed_at=timezone.now())
        updated = client.get("/api/admin/dashboard/?priority=high")
        self.assertEqual(updated.data["summary"]["priority_counts"]["high"], expected["high"] - 1)
        self.assertNotIn(urgent[0].pk, [row["id"] for row in updated.data["priority_routes"]])

    def test_allowed_contact_outcome_is_recorded_without_note(self):
        response = self.client_for().post(f"/api/routes/{self.route.pk}/contact/",
                                          {"outcome": ContactResult.Outcome.NO_ANSWER, "note": ""})
        self.assertEqual(response.status_code, 201)
        saved = ContactResult.objects.get(pk=response.data["id"])
        self.assertEqual(saved.note, "")
        self.assertEqual(saved.outcome, ContactResult.Outcome.NO_ANSWER)

    def test_persistent_technical_admin_is_not_a_medical_reviewer(self):
        workspace = create_demo_workspace()
        workspace.kind = Workspace.Kind.PERSISTENT
        workspace.expires_at = None
        workspace.save(update_fields=["kind", "expires_at"])
        route = Route.objects.filter(workspace=workspace).select_related("study").first()
        route.study.conclusion = SENTINEL
        route.study.save(update_fields=["conclusion"])
        user = get_user_model().objects.create_user("technical-admin-test", is_staff=True)
        Membership.objects.create(workspace=workspace, user=user, role=Membership.Role.ADMIN)
        client = APIClient()
        client.force_authenticate(user)
        response = client.get(f"/api/routes/{route.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(SENTINEL, response.content.decode("utf-8"))
        self.assertNotIn("conclusion", response.data)

    def test_front_desk_never_receives_clinical_dto_even_with_reviewer_record(self):
        MedicalReviewer.objects.create(workspace=self.workspace, user=self.user, verified=True,
                                       verification_reference="synthetic-test-only")
        response = self.client_for().get(f"/api/admin/routes/{self.route.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(SENTINEL, response.content.decode("utf-8"))
        self.assertEqual(self.client_for().get(f"/api/routes/{self.route.pk}/").status_code, 403)

    def test_document_metadata_is_aggregate_only(self):
        response = self.client_for().get(f"/api/admin/routes/{self.route.pk}/")
        self.assertEqual(response.status_code, 200)
        step = next(row for row in response.data["steps"] if row["id"] == self.document.step_id)
        self.assertNotIn("documents", step)
        self.assertNotIn("download_url", step)
        self.assertEqual(set(step["confirmation"]), {"kind", "count", "received"})
        self.assertNotIn(SENTINEL, response.content.decode("utf-8"))
