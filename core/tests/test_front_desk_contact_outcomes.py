"""Structured front desk contact outcomes never imply medical completion."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from core.demo import create_demo_workspace
from core.models import ContactResult, Membership, Route, RouteStep, Task


class FrontDeskContactOutcomeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.workspace = create_demo_workspace()
        cls.user = get_user_model().objects.create_user("front-desk-outcome", password="local-test-only-password")
        Membership.objects.create(workspace=cls.workspace, user=cls.user, role=Membership.Role.FRONT_DESK)
        cls.route = Route.objects.filter(workspace=cls.workspace, status=Route.Status.ACTIVE).first()

    def client_for(self):
        client = APIClient()
        client.force_authenticate(self.user)
        return client

    def test_needs_doctor_creates_one_open_organisational_handoff(self):
        client = self.client_for()
        url = f"/api/routes/{self.route.pk}/contact/"
        for _ in range(2):
            response = client.post(url, {"outcome": ContactResult.Outcome.NEEDS_DOCTOR, "note": ""})
            self.assertEqual(response.status_code, 201)
        self.assertEqual(ContactResult.objects.filter(route=self.route, outcome=ContactResult.Outcome.NEEDS_DOCTOR).count(), 2)
        handoffs = Task.objects.filter(route=self.route, kind=Task.Kind.REVIEW,
                                       title="Передать вопрос медицинскому специалисту", status=Task.Status.OPEN)
        self.assertEqual(handoffs.count(), 1)
        self.assertIsNone(handoffs.get().assignee_id)
        self.assertEqual(client.get(f"/api/admin/routes/{self.route.pk}/").status_code, 200)
        self.route.refresh_from_db()
        self.assertEqual(self.route.status, Route.Status.ACTIVE)

    def test_refused_visit_does_not_complete_medical_step(self):
        step = RouteStep.objects.filter(route=self.route).first()
        before = step.status
        response = self.client_for().post(f"/api/routes/{self.route.pk}/contact/",
                                          {"outcome": ContactResult.Outcome.REFUSED_VISIT, "note": ""})
        self.assertEqual(response.status_code, 201)
        step.refresh_from_db()
        self.assertEqual(step.status, before)
        self.assertEqual(self.client_for().get(f"/api/admin/routes/{self.route.pk}/").status_code, 200)
        self.route.refresh_from_db()
        self.assertEqual(self.route.status, Route.Status.ACTIVE)
